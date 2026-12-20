"""Moduli ricostruiti dai titolari (ruolo Transfermarkt): difesa a 3 / a 4, una punta / due.
Gialli della squadra rispetto alla sua media stagionale e a quella che l'avversaria fa prendere."""
import json, re, unicodedata, math, sys
from collections import defaultdict
sys.path.insert(0, ".")
tm = json.load(open("data/tm_positions.json"))
def norm(n):
    n = unicodedata.normalize("NFKD", n or ""); n = "".join(c for c in n if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", n.lower().strip())
WIDE = {"Left Winger", "Right Winger"}
recs = []
for code in ["SA", "PL", "PD", "BL1", "FL1", "DED", "PPL", "ELC"]:
    c = json.load(open(f"data/penalties/{code}_matches.json"))
    for mid, d in c.items():
        if not d.get("lineup_ids"):
            continue
        players = d.get("players", {}); pos = d.get("player_positions", {})
        side = defaultdict(lambda: defaultdict(int))
        for pid in d["lineup_ids"]:
            pl = players.get(str(pid)) or {}
            role = (tm.get(norm(pl.get("name"))) or {}).get("position") or pos.get(str(pid))
            side[pl.get("team_id")][role] += 1
        yel = defaultdict(int)
        for x in d.get("cards", []):
            if x.get("card") in ("YELLOW", "YELLOW_RED"):
                t = (players.get(str(x.get("player_id"))) or {}).get("team_id")
                if t is None:
                    t = x.get("team_id")
                yel[t] += 1
        for t, o in ((d["home_id"], d["away_id"]), (d["away_id"], d["home_id"])):
            r = side[t]
            if sum(r.values()) < 10:
                continue
            back = "difesa a 3" if r["Centre-Back"] >= 3 else "difesa a 4"
            front = "2 punte" if r["Centre-Forward"] >= 2 else "1 punta"
            wings = "con ali" if sum(r[w] for w in WIDE) >= 2 else "senza ali"
            recs.append({"lg": code, "team": t, "opp": o, "y": yel[t], "back": back, "front": front, "wings": wings,
                         "home": t == d["home_id"], "mid": mid})
# medie stagionali: gialli presi dalla squadra, gialli fatti prendere dall'avversaria
tf = defaultdict(lambda: [0, 0]); ta = defaultdict(lambda: [0, 0]); lg = defaultdict(lambda: [0, 0])
for r in recs:
    tf[(r["lg"], r["team"])][0] += 1; tf[(r["lg"], r["team"])][1] += r["y"]
    ta[(r["lg"], r["opp"])][0] += 1; ta[(r["lg"], r["opp"])][1] += r["y"]
    lg[r["lg"]][0] += 1; lg[r["lg"]][1] += r["y"]
for r in recs:
    L = lg[r["lg"]][1] / lg[r["lg"]][0]
    f = tf[(r["lg"], r["team"])]; a = ta[(r["lg"], r["opp"])]
    r["exp"] = (f[1] / f[0]) * (a[1] / a[0]) / L
byform = {}
for r in recs:
    byform[(r["mid"], r["team"])] = r
print("squadre-partita:", len(recs))
def ratio(sel, label):
    y = sum(r["y"] for r in sel); e = sum(r["exp"] for r in sel)
    se = math.sqrt(e) / e if e else 0
    print(f"  {label:45s} n={len(sel):5d}  rapporto {y / e:.2f} ±{1.96 * se:.2f}")
print("Modulo della squadra (gialli suoi, rispetto alla sua media):")
for k in ("back", "front", "wings"):
    for v in sorted({r[k] for r in recs}):
        ratio([r for r in recs if r[k] == v], v)
print("Modulo contro modulo (gialli della squadra):")
for mine in ("difesa a 3", "difesa a 4"):
    for theirs in ("difesa a 3", "difesa a 4"):
        sel = [r for r in recs if r["back"] == mine and byform.get((r["mid"], r["opp"]), {}).get("back") == theirs]
        ratio(sel, f"{mine} contro {theirs}")
for mine in ("1 punta", "2 punte"):
    for theirs in ("difesa a 3", "difesa a 4"):
        sel = [r for r in recs if byform.get((r["mid"], r["opp"]), {}).get("front") == mine and r["back"] == theirs]
        ratio(sel, f"la mia {theirs} contro {mine} avversarie")
for theirs in ("con ali", "senza ali"):
    sel = [r for r in recs if r["back"] == "difesa a 4" and byform.get((r["mid"], r["opp"]), {}).get("wings") == theirs]
    ratio(sel, f"difesa a 4 contro avversaria {theirs}")
