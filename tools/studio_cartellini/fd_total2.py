"""Modello dei gialli totali della partita. Regressione di Poisson sui fattori dello studio,
imparata fino al 2018-19 e provata dal 2019-20 in poi. Confronto su Over 2,5 / 3,5 / 4,5 / 5,5."""
import os, pickle, sys, math
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fd_load import CSV_DIR, WORK_DIR

R = [r for r in pickle.load(open(os.path.join(WORK_DIR, "fd_rows.pkl"), "rb")) if r["rnd"] > 0.08 and r["bal"] is not None]

def feats(r, which):
    x = [1.0, math.log(r["noref"])]
    if "ref" in which:
        x.append(math.log(r["refm"]))
    if "derby" in which:
        x += [1.0 if r["derby"] == "stessa città/zona" else 0.0, 1.0 if r["derby"] == "grande rivalità" else 0.0]
    if "bal" in which:
        b = abs(r["bal"]); x += [b, b * b]
    if "phase" in which:
        x += [1.0 if r["rnd"] >= 0.9 else 0.0, 1.0 if 0.8 <= r["rnd"] < 0.9 else 0.0, 1.0 if r["rnd"] < 0.3 else 0.0]
    return x

def fit(rows, which):
    X = [feats(r, which) for r in rows]; Y = [r["y"] for r in rows]
    k = len(X[0]); w = [0.0] * k; w[1] = 1.0
    for _ in range(12):  # IRLS Poisson
        g = [0.0] * k; H = [[0.0] * k for _ in range(k)]
        for x, y in zip(X, Y):
            mu = math.exp(sum(a * b for a, b in zip(w, x)))
            for i in range(k):
                g[i] += (y - mu) * x[i]
                for j in range(i, k):
                    H[i][j] += mu * x[i] * x[j]
        for i in range(k):
            for j in range(i):
                H[i][j] = H[j][i]
        # risolve H d = g (Gauss)
        A = [H[i][:] + [g[i]] for i in range(k)]
        for i in range(k):
            p = max(range(i, k), key=lambda r_: abs(A[r_][i])); A[i], A[p] = A[p], A[i]
            for r_ in range(k):
                if r_ != i:
                    f = A[r_][i] / A[i][i]
                    A[r_] = [a - f * b for a, b in zip(A[r_], A[i])]
        w = [w[i] + A[i][k] / A[i][i] for i in range(k)]
    return w

def pois_cdf(k, mu):
    s = t = math.exp(-mu)
    for i in range(1, k + 1):
        t *= mu / i; s += t
    return s


def calfit(ps, ys):
    a, b = 0.0, 1.0
    for _ in range(25):
        g0 = g1 = h0 = h1 = h2 = 0
        for p, y in zip(ps, ys):
            x = math.log(p / (1 - p)); q = 1 / (1 + math.exp(-(a + b * x))); e = y - q; w_ = q * (1 - q)
            g0 += e; g1 += e * x; h0 += w_; h1 += w_ * x; h2 += w_ * x * x
        D = h0 * h2 - h1 * h1; a += (h2 * g0 - h1 * g1) / D; b += (h0 * g1 - h1 * g0) / D
    return a, b
def over(mu, line):
    return min(max(1 - pois_cdf(int(line), mu), 1e-6), 1 - 1e-6)
LINES = (2.5, 3.5, 4.5, 5.5)
prev = {}
from collections import defaultdict
acc = defaultdict(lambda: [0, 0])
for r in R:
    acc[(r["div"], r["season"])][0] += 1; acc[(r["div"], r["season"])][1] += r["y"]
def lg_prev(r):
    p = acc.get((r["div"], r["season"] - 1))
    return p[1] / p[0] if p and p[0] else 3.7
def run(train, cal, test, which, label, show=False):
    w = fit(train, which) if which is not None else None
    mu = (lambda r: math.exp(sum(a * b for a, b in zip(w, feats(r, which))))) if w else lg_prev
    out = []
    for line in LINES:
        a, b = calfit([over(mu(r), line) for r in cal], [r["y"] > line for r in cal])
        ll = 0.0
        for r in test:
            x = math.log(over(mu(r), line) / (1 - over(mu(r), line))); p = 1 / (1 + math.exp(-(a + b * x)))
            ll += -math.log(p if r["y"] > line else 1 - p)
        out.append(ll / len(test))
    return out, w
for name, tr, cal, te in (("scelta: impara <=2014, taratura 2015-18, prova 2019-22", lambda r: r["season"] <= 2014, lambda r: 2015 <= r["season"] <= 2018, lambda r: 2019 <= r["season"] <= 2022),
                          ("verifica finale: impara <=2018, taratura 2019-22, prova 2023-27", lambda r: r["season"] <= 2018, lambda r: 2019 <= r["season"] <= 2022, lambda r: r["season"] >= 2023)):
    TR = [r for r in R if tr(r)]; CA = [r for r in R if cal(r)]; TE = [r for r in R if te(r)]
    print(f"\n{name}: prova su {len(TE)} partite")
    base, _ = run(TR, CA, TE, None, "media")
    print(f"  {'media del campionato':36s}", " ".join(f"{v:.4f}" for v in base))
    for which in ([], ["ref"], ["derby", "bal", "phase"], ["ref", "derby", "bal", "phase"]):
        ll, w = run(TR, CA, TE, which, str(which))
        gain = sum((1 - a / b) for a, b in zip(ll, base)) / len(LINES) * 100
        print(f"  {'squadre' + ''.join(' + ' + x for x in which):36s}", " ".join(f"{v:.4f}" for v in ll), f" {gain:+.2f}%")
