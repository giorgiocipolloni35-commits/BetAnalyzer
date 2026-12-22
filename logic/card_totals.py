"""Gialli totali della partita: numero atteso e probabilità di Over 2,5 / 3,5 / 4,5 / 5,5.

Modello imparato su 25 anni di partite (football-data, 2000-2027, 20 campionati), vedi
docs/cartellini_studio_25_anni.md. Prova sulle stagioni 2023-27 mai viste: errore più basso
dell'1,2% rispetto alla sola media del campionato (sui singoli giocatori i fattori danno lo 0,1-0,3%).

Atteso di base: gialli che prende di solito ciascuna squadra × gialli che fa prendere
l'avversaria, stagione in corso tirata verso la stagione scorsa (K partite). Poi arbitro,
derby, equilibrio della partita e fase della stagione. Infine una taratura per ogni linea.
"""
import math

K = 8                 # partite "finte" della stagione scorsa nella media della squadra
HOME, AWAY = 0.94, 1.06
# log(atteso) = W0 + W1·log(base) + W2·log(arbitro) + derby città + grande rivalità
#               + W5·|equilibrio| + W6·|equilibrio|² + ultimo 10% + 80-90% + primo 30%
W = [0.2339, 0.8315, 0.43, 0.1132, 0.2595, 0.0396, -0.3769, -0.074, -0.0275, 0.0447]
CAL = {2.5: (0.3842, 0.7436), 3.5: (0.1927, 0.7831), 4.5: (0.0229, 0.7704), 5.5: (-0.1746, 0.7532)}
LINES = (2.5, 3.5, 4.5, 5.5)
# Livello del campionato in corso (23/12/2026): ogni stagione e ogni campionato fischiano a modo loro
# (Serie A 2026/27: attesi 3,84, veri 3,32). Vedi league_level_factor.
LEVEL_K, SKIP_FIRST = 40, 20
LEVEL = 1.033   # 2023-27: gialli veri 4,10 contro 3,97 del modello prima della taratura
BIG_RIVALRY = {frozenset(p) for p in (("real madrid", "barcelona"), ("inter", "juventus"), ("milan", "juventus"),
                                      ("liverpool", "manchester united"), ("arsenal", "manchester united"),
                                      ("chelsea", "liverpool"), ("napoli", "juventus"), ("roma", "napoli"),
                                      ("athletic", "real madrid"), ("dortmund", "bayern"), ("paris", "marseille"),
                                      ("ajax", "feyenoord"), ("ajax", "psv"), ("porto", "benfica"), ("porto", "sporting"),
                                      ("leeds", "manchester united"))}


def _yellows_by_team(d):
    players = d.get("players") or {}
    out = {}
    for c in d.get("cards") or []:
        if c.get("card") not in ("YELLOW", "YELLOW_RED"):
            continue
        t = (players.get(str(c.get("player_id"))) or {}).get("team_id") or c.get("team_id")
        if t is not None:
            out[t] = out.get(t, 0) + 1
    return out


def _add_match(teams, lg, season, home_id, away_id, home_y, away_y):
    for t, y, against in ((home_id, home_y, away_y), (away_id, away_y, home_y)):
        s = teams.setdefault(t, {"cur": [0, 0, 0], "prev": [0, 0, 0]})[season]
        s[0] += 1; s[1] += y; s[2] += against
        lg[season][0] += 1; lg[season][1] += y


def team_rates(cache, current_ids):
    """Per squadra: partite e gialli presi / fatti prendere, stagione in corso e scorsa.
    Più la media del campionato (gialli a squadra a partita) delle due stagioni."""
    teams = {}
    lg = {"cur": [0, 0], "prev": [0, 0]}
    for mid, d in cache.items():
        h, a = d.get("home_id"), d.get("away_id")
        if h is None or a is None or not d.get("lineup_ids"):
            continue
        season = "cur" if current_ids is None or str(mid) in current_ids else "prev"
        y = _yellows_by_team(d)
        _add_match(teams, lg, season, h, a, y.get(h, 0), y.get(a, 0))
    return teams, lg


def _league_level(lg):
    cur, prev = lg["cur"], lg["prev"]
    if cur[0] >= 40:            # 20 partite = 40 squadre-partita
        return cur[1] / cur[0]
    return prev[1] / prev[0] if prev[0] else 1.85


def base_expected(home_id, away_id, teams, lg):
    Lc = _league_level(lg)

    def rate(t, idx):
        s = teams.get(t) or {"cur": [0, 0, 0], "prev": [0, 0, 0]}
        prev = s["prev"]
        prior = prev[idx] / prev[0] if prev[0] >= 10 else Lc * 1.05   # neopromosse: un filo sopra
        cur = s["cur"]
        return (cur[idx] + prior * K) / (cur[0] + K)

    hf, ha = rate(home_id, 1), rate(home_id, 2)
    af, aa = rate(away_id, 1), rate(away_id, 2)
    return hf * aa / Lc * HOME + af * ha / Lc * AWAY


def replay_season(matches, teams, lg, total_rounds):
    """Rigioca la stagione: ogni giornata prevista solo con quelle prima. teams e lg arrivano con la
    sola stagione scorsa. matches: [(giornata, casa, ospiti, gialli casa, gialli ospiti)].
    Dopo ogni giornata dà (giornata, gialli attesi fin qui, gialli veri fin qui); le prime 20
    partite non contano, perché la media del campionato non c'è ancora."""
    rounds = {}
    for m in matches:
        rounds.setdefault(int(m[0]), []).append(m)
    seen = 0
    expected = actual = 0.0
    for rnd in sorted(rounds):
        for _, h, a, hy, ay in rounds[rnd]:
            if seen >= SKIP_FIRST:
                expected += _mu(base_expected(h, a, teams, lg), phase=rnd / total_rounds) * LEVEL
                actual += hy + ay
        for _, h, a, hy, ay in rounds[rnd]:
            _add_match(teams, lg, "cur", h, a, hy, ay)
            seen += 1
        yield rnd, expected, actual


def level_from(expected, actual):
    """Rapporto veri/attesi, tirato verso 1 come se ci fossero altre LEVEL_K partite giuste."""
    return (actual + 4 * LEVEL_K) / (expected + 4 * LEVEL_K)


def league_level_factor(cache, current_ids, total_rounds):
    """Quanto il modello va alzato o abbassato in questo campionato quest'anno (1 = va bene così)."""
    if not current_ids or not total_rounds:
        return 1.0
    prev = {k: d for k, d in cache.items() if str(k) not in current_ids}
    teams, lg = team_rates(prev, set())
    matches = []
    for k, d in cache.items():
        h, a = d.get("home_id"), d.get("away_id")
        if str(k) not in current_ids or h is None or a is None or not d.get("lineup_ids") or not d.get("matchday"):
            continue
        y = _yellows_by_team(d)
        matches.append((d["matchday"], h, a, y.get(h, 0), y.get(a, 0)))
    expected = actual = 0.0
    for _, expected, actual in replay_season(matches, teams, lg, total_rounds):
        pass
    return level_from(expected, actual)


def rivalry_kind(home_name, away_name, is_derby):
    h, a = (home_name or "").lower(), (away_name or "").lower()
    for pair in BIG_RIVALRY:
        x, y = tuple(pair)
        if (x in h and y in a) or (y in h and x in a):
            return "grande rivalità"
    return "derby" if is_derby else None


def _mu(base, ref_mult=1.0, rivalry=None, p_home=None, p_away=None, phase=None):
    ref_mult = min(max(ref_mult or 1.0, 0.6), 1.6)
    bal = abs(p_home - p_away) if p_home is not None and p_away is not None else 0.25
    ph = phase or 0.5
    x = [1.0, math.log(max(base, 0.5)), math.log(ref_mult),
         1.0 if rivalry == "derby" else 0.0, 1.0 if rivalry == "grande rivalità" else 0.0,
         bal, bal * bal,
         1.0 if ph >= 0.9 else 0.0, 1.0 if 0.8 <= ph < 0.9 else 0.0, 1.0 if ph < 0.3 else 0.0]
    return math.exp(sum(w * v for w, v in zip(W, x)))


def predict(base, ref_mult=1.0, rivalry=None, p_home=None, p_away=None, phase=None, level=1.0):
    """Atteso e probabilità (0-100) di superare ogni linea. level: vedi league_level_factor."""
    mu = _mu(base, ref_mult, rivalry, p_home, p_away, phase) * level
    over = {}
    for line in LINES:
        k = int(line)
        term = cdf = math.exp(-mu)
        for i in range(1, k + 1):
            term *= mu / i; cdf += term
        p = min(max(1 - cdf, 1e-4), 1 - 1e-4)
        a, b = CAL[line]
        z = a + b * math.log(p / (1 - p))
        over[str(line)] = round(100 / (1 + math.exp(-z)), 1)
    return {"expected": round(mu * LEVEL, 1), "over": over}
