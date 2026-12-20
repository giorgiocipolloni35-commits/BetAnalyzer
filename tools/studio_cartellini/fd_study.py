"""25 anni di gialli per partita (football-data). Per ogni partita un "atteso" fatto solo con dati
precedenti: squadra (gialli presi), avversaria (gialli che fa prendere), campionato, arbitro.
Poi: in quali situazioni i gialli veri si scostano dall'atteso."""
import sys, math, json
from collections import defaultdict
import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fd_load import CSV_DIR, WORK_DIR
import fd_load

rows = fd_load.load(CSV_DIR)
rows.sort(key=lambda r: (r["div"], r["season"], r["date"]))
names = defaultdict(set)
for r in rows:
    names[r["div"]].update((r["home"], r["away"]))

# ── Derby: stessa città / zona, e grandi rivalità tra città diverse ──
CITY = {
    "London": ["Arsenal", "Chelsea", "Tottenham", "West Ham", "Fulham", "Crystal Palace", "Brentford", "QPR", "Charlton", "Wimbledon", "Millwall", "AFC Wimbledon", "Leyton Orient", "Barnet", "Dag and Red", "Sutton"],
    "Manchester": ["Man United", "Man City"], "Liverpool": ["Liverpool", "Everton"],
    "WestMidlands": ["Aston Villa", "Birmingham", "West Brom", "Wolves", "Walsall", "Coventry"],
    "Sheffield": ["Sheffield United", "Sheffield Weds"], "Bristol": ["Bristol City", "Bristol Rvs"],
    "Nottingham": ["Nott'm Forest", "Notts County"], "NorthEast": ["Newcastle", "Sunderland", "Middlesbrough"],
    "EastAnglia": ["Norwich", "Ipswich"], "Lancashire": ["Blackburn", "Burnley", "Preston", "Blackpool", "Bolton", "Wigan"],
    "Yorkshire": ["Leeds", "Huddersfield", "Bradford", "Barnsley", "Hull", "Rotherham", "Doncaster"],
    "SouthCoast": ["Southampton", "Portsmouth", "Brighton", "Bournemouth"], "Wales": ["Cardiff", "Swansea", "Newport County", "Wrexham"],
    "Milano": ["Milan", "Inter"], "Roma": ["Roma", "Lazio"], "Torino": ["Juventus", "Torino"], "Genova": ["Genoa", "Sampdoria"],
    "Verona": ["Verona", "Chievo"], "Toscana": ["Fiorentina", "Empoli", "Pisa", "Livorno", "Siena"],
    "Madrid": ["Real Madrid", "Ath Madrid", "Getafe", "Leganes", "Vallecano", "Alcorcon", "Rayo Majadahonda"],
    "Sevilla": ["Sevilla", "Betis"], "Barcelona": ["Barcelona", "Espanol", "Girona"],
    "Euskadi": ["Ath Bilbao", "Sociedad", "Alaves", "Eibar", "Osasuna"], "Valencia": ["Valencia", "Levante", "Villarreal", "Elche"],
    "Galicia": ["Celta", "La Coruna"], "Asturias": ["Sp Gijon", "Oviedo"], "Andalucia": ["Malaga", "Granada", "Almeria", "Cadiz"],
    "Ruhr": ["Dortmund", "Schalke 04", "Bochum", "Duisburg"], "Rhein": ["FC Koln", "M'gladbach", "Leverkusen", "Fortuna Dusseldorf"],
    "Hamburg": ["Hamburg", "St Pauli"], "Berlin": ["Hertha", "Union Berlin"], "Munchen": ["Bayern Munich", "Munich 1860"],
    "Nord": ["Werder Bremen", "Hamburg", "Hannover", "Wolfsburg", "Braunschweig"], "Sud": ["Stuttgart", "Karlsruhe", "Freiburg", "Hoffenheim"],
    "NordFR": ["Lille", "Lens", "Valenciennes"], "RhoneFR": ["Lyon", "St Etienne"], "AzurFR": ["Nice", "Monaco", "Marseille"],
    "Glasgow": ["Celtic", "Rangers", "Partick"], "Edinburgh": ["Hearts", "Hibernian"], "Dundee": ["Dundee", "Dundee United"],
    "Lisboa": ["Benfica", "Sp Lisbon", "Belenenses", "Estrela"], "Porto": ["Porto", "Boavista"],
    "Athina": ["Olympiakos", "Panathinaikos", "AEK"], "Istanbul": ["Galatasaray", "Fenerbahce", "Besiktas", "Buyuksehyr", "Kasimpasa", "Istanbulspor", "Karagumruk"],
    "Bruxelles": ["Anderlecht", "St. Gilloise", "RWD Molenbeek"], "Brugge": ["Club Brugge", "Cercle Brugge"],
    "Rotterdam": ["Feyenoord", "Sparta Rotterdam", "Excelsior"],
}
RIVALS = [("Liverpool", "Man United"), ("Inter", "Juventus"), ("Milan", "Juventus"), ("Real Madrid", "Barcelona"),
          ("Ajax", "Feyenoord"), ("Ajax", "PSV Eindhoven"), ("Paris SG", "Marseille"), ("Porto", "Benfica"), ("Porto", "Sp Lisbon"),
          ("Dortmund", "Bayern Munich"), ("Arsenal", "Man United"), ("Chelsea", "Liverpool"), ("Roma", "Napoli"),
          ("Ath Bilbao", "Real Madrid"), ("Leeds", "Man United"), ("Celtic", "Rangers"), ("Fenerbahce", "Galatasaray"),
          ("Olympiakos", "Panathinaikos"), ("Club Brugge", "Anderlecht"), ("Standard", "Anderlecht"), ("Napoli", "Juventus")]
city_of = {}
for c, ts in CITY.items():
    for t in ts:
        city_of.setdefault(t, c)
rival = {frozenset(p) for p in RIVALS}
seen_all = set().union(*names.values())
missing = sorted({t for ts in CITY.values() for t in ts} - seen_all)

def derby(h, a):
    if frozenset((h, a)) in rival:
        return "grande rivalità"
    if city_of.get(h) and city_of.get(h) == city_of.get(a):
        return "stessa città/zona"
    return None

# ── Atteso, solo con dati precedenti ──
K = 8  # partite "finte" verso la media
out = []
for (div, season), ms in sorted(defaultdict(list, {}).items()):
    pass
groups = defaultdict(list)
for r in rows:
    groups[(r["div"], r["season"])].append(r)
prev_team = {}   # (div, team) -> (for, against) a partita nella stagione prima
ref_hist = defaultdict(lambda: [0, 0])  # arbitro -> partite, gialli (tutte le stagioni precedenti)
lg_prev = {}
for (div, season) in sorted(groups):
    ms = groups[(div, season)]
    teams = {t for m in ms for t in (m["home"], m["away"])}
    n_rounds = (len(teams) - 1) * 2
    L = lg_prev.get(div, 3.6) / 2  # gialli a squadra a partita
    lg = [0, 0]
    T = defaultdict(lambda: [0, 0, 0, 0])  # partite, gialli presi, gialli fatti prendere, punti
    played = defaultdict(int)
    GD = defaultdict(int)
    last_meeting = {}
    for m in ms:
        h, a = m["home"], m["away"]
        Lc = (lg[1] / lg[0] / 2) if lg[0] >= 20 else L  # media corrente del campionato (a squadra)
        def rate(t, idx):
            p = prev_team.get((div, t))
            prior = (p[idx - 1] if p else Lc * 1.05)  # neopromosse: un filo sopra la media
            n, s = T[t][0], T[t][idx]
            return (s + prior * K) / (n + K)
        hf, ha = rate(h, 1), rate(h, 2)
        af, aa = rate(a, 1), rate(a, 2)
        exp_h = Lc * (hf / Lc) * (aa / Lc) * 0.94   # in casa se ne prendono meno
        exp_a = Lc * (af / Lc) * (ha / Lc) * 1.06
        refm = 1.0
        if m["ref"]:
            rn, ry = ref_hist[m["ref"]]
            if rn:
                refm = ((ry + Lc * 2 * 15) / (rn + 15)) / (Lc * 2)
        # classifica prima della partita
        table = sorted(teams, key=lambda t: (-T[t][3], -GD[t]))
        pos = {t: i + 1 for i, t in enumerate(table)}
        rnd = max(played[h], played[a]) + 1
        nteams = len(teams)
        pts = {t: T[t][3] for t in teams}
        def stake(t):
            if rnd < n_rounds * 0.75:
                return None
            rel_line = sorted(pts.values(), reverse=True)[nteams - 4] if nteams > 4 else 0
            top = sorted(pts.values(), reverse=True)[min(3, nteams - 1)]
            left = (n_rounds - played[t]) * 3
            near_rel = abs(pts[t] - rel_line) <= 6
            near_top = abs(pts[t] - top) <= 6 or pos[t] <= 2
            return "lotta" if (near_rel or near_top) else "niente in palio"
        sh, sa = stake(h), stake(a)
        bal = None
        if m["oh"] and m["oa"] and m["od"]:
            ih, idr, ia = 1 / m["oh"], 1 / m["od"], 1 / m["oa"]
            s = ih + idr + ia
            bal = (ih - ia) / s
        key = frozenset((h, a))
        lm = last_meeting.get(key) or prev_team.get(("meet", div, key))
        out.append({"div": div, "season": season, "month": m["date"].month, "dow": m["date"].weekday(),
                    "y": m["hy"] + m["ay"], "yh": m["hy"], "ya": m["ay"], "exp": (exp_h + exp_a) * refm,
                    "exp_h": exp_h * refm, "exp_a": exp_a * refm, "noref": exp_h + exp_a, "refm": refm,
                    "has_ref": m["ref"] is not None and ref_hist[m["ref"]][0] >= 10,
                    "derby": derby(h, a), "bal": bal, "rnd": rnd / n_rounds,
                    "stake": (sh, sa), "promoted": ((div, h) not in prev_team, (div, a) not in prev_team),
                    "last": lm, "reds_last": None, "fouls": (m["hf"], m["af"]),
                    "early": rnd <= 5, "goals": (m["hg"], m["ag"]), "pos": (pos[h], pos[a], nteams)})
        # aggiorna
        T[h][0] += 1; T[h][1] += m["hy"]; T[h][2] += m["ay"]
        T[a][0] += 1; T[a][1] += m["ay"]; T[a][2] += m["hy"]
        if m["hg"] is not None and m["ag"] is not None:
            T[h][3] += 3 if m["hg"] > m["ag"] else 1 if m["hg"] == m["ag"] else 0
            T[a][3] += 3 if m["ag"] > m["hg"] else 1 if m["hg"] == m["ag"] else 0
            GD[h] += m["hg"] - m["ag"]; GD[a] += m["ag"] - m["hg"]
        played[h] += 1; played[a] += 1
        lg[0] += 1; lg[1] += m["hy"] + m["ay"]
        last_meeting[key] = {"y": m["hy"] + m["ay"], "exp": out[-1]["exp"], "reds": m["hr"] + m["ar"]}
        if m["ref"]:
            ref_hist[m["ref"]][0] += 1; ref_hist[m["ref"]][1] += m["hy"] + m["ay"]
    for t in teams:
        if T[t][0]:
            prev_team[(div, t)] = (T[t][1] / T[t][0], T[t][2] / T[t][0])
    for key, v in last_meeting.items():
        prev_team[("meet", div, key)] = v
    lg_prev[div] = lg[1] / lg[0] if lg[0] else 3.6

json.dump({"missing_names": missing}, open(os.path.join(WORK_DIR, "fd_missing.json"), "w"))
import pickle
pickle.dump(out, open(os.path.join(WORK_DIR, "fd_rows.pkl"), "wb"))
print("partite analizzate:", len(out), " nomi derby non trovati:", len(missing))
